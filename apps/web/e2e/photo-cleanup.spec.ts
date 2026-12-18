import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { writeDogJpegFixture } from './helpers';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/config/public', route => route.fulfill({ json: {
    photo_cleanup_enabled: true, face_privacy_available: true,
    support_email: 'support@example.com', hd_price_label: '$9.99',
    app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait',
    public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api'
  } }));
  await page.route('**/api/styles', route => route.fulfill({ json: [{
    key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Dog portrait'
  }] }));
});

for (const width of [390, 1280]) {
  test(`shows prepared photo and confirmation at ${width}px without starting generation`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    let renders = 0;
    let uploadBody = '';
    await page.route('**/api/previews', route => { renders++; return route.abort(); });
    await page.route('**/api/uploads/dog-photo', route => {
      uploadBody = route.request().postDataBuffer()?.toString('utf8') ?? '';
      return route.fulfill({ json: {
      upload_id: 'upl_cleaned', cleanup_method: 'mask', faces_masked: 1, face_privacy_requested: true,
      prepared_thumbnail_url: '/assets/style-previews/regal-court.jpg?prepared=1',
      normalized_asset_id: 'uploads/upl_cleaned/normalized.png', face_crop_asset_id: 'uploads/upl_cleaned/face-crop.png',
      validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 90, face_visible: true, reasons: [] }
      } });
    });
    await page.goto('/');
    await expect(page.getByText(/People in the background are okay/)).toBeVisible();
    await page.getByRole('checkbox', { name: /Cover detected human faces/ }).check();
    await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
    await expect(page.getByText('Detected human faces covered. Original dog detail preserved.')).toBeVisible();
    await expect(page.locator('.upload-preview')).toHaveAttribute('src', /prepared=1/);
    const render = page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' });
    await expect(render).toBeEnabled();
    expect(renders).toBe(0);
    expect(uploadBody).toMatch(/name="mask_human_faces"\r\n\r\ntrue/);

    await page.getByRole('checkbox', { name: /Cover detected human faces/ }).uncheck();
    await expect(page.locator('.upload-preview')).toHaveCount(0);
    await expect(render).toBeDisabled();
    await expect(page.getByText('Choose your dog photo to apply this privacy setting.')).toBeVisible();

    await page.route('**/api/uploads/dog-photo', route => route.fulfill({ status: 422, json: {
      detail: { validation: { allowed: false, reasons: ['Choose a clear photo of one dog with the face visible. Avoid people covering your dog.'] } }
    } }));
    await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
    await expect(page.getByText('Choose a clear photo of one dog with the face visible. Avoid people covering your dog.')).toBeVisible();
    await expect(page.getByText('Detected human faces covered. Original dog detail preserved.')).toHaveCount(0);
    await expect(page.locator('.upload-preview')).toBeVisible();
    await expect(render).toBeDisabled();
  });
}

test('cleanup unavailability keeps rendering disabled and shows a retry message', async ({ page }) => {
  await page.route('**/api/uploads/dog-photo', route => route.fulfill({ status: 503, json: {
    detail: { validation: { allowed: false, reasons: ['We could not check your photo right now. Please wait a moment, then choose the photo again to retry.'] } }
  } }));
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await expect(page.getByText('We could not check your photo right now. Please wait a moment, then choose the photo again to retry.')).toBeVisible();
  await expect(page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' })).toBeDisabled();
});

test('an artwork verification failure shows no generated image or purchase action', async ({ page }) => {
  await page.route('**/api/uploads/dog-photo', route => route.fulfill({ json: {
    upload_id: 'upl_people_allowed', cleanup_method: 'none', faces_masked: 0, face_privacy_requested: false,
    prepared_thumbnail_url: '/assets/style-previews/regal-court.jpg?prepared=1',
    validation: { allowed: true, dog_count: 1, human_count: 1, quality_score: 90, face_visible: true, reasons: [] }
  } }));
  await page.route('**/api/previews', route => route.fulfill({ json: {
    preview_set_id: 'ps_quality_failed', status: 'failed', expected_image_count: 1, images: [],
    error_message: 'The artwork did not pass our dog-only quality check. Please try again.'
  } }));
  await page.goto('/');
  await page.locator('input[type=file]').setInputFiles(writeDogJpegFixture());
  await expect(page.locator('.upload-copy')).toContainText('Photo ready.');
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
  await expect(page.getByRole('heading', { name: 'Your preview needs another try.' })).toBeVisible();
  await expect(page.locator('.generation-state')).toContainText('Your photo is still here');
  await expect(page.locator('.preview-card img')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Get HD Digital/ })).toHaveCount(0);
});
