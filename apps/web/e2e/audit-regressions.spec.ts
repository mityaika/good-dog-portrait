import { expect, Page } from '@playwright/test';
import { test } from './mock-api.fixture';
import { localUrl, stylePreviewPath, uploadDogPhoto } from './helpers';

async function shell(page: Page) {
  await page.route('**/api/config/public', r => r.fulfill({ json: { app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait',
    support_email: 'support@example.com', hd_price_label: '$9.99', public_site_url: localUrl('/'), public_api_url: localUrl('/api') } }));
  await page.route('**/api/styles', r => r.fulfill({ json: [
    { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Portrait' },
    { key: 'rococo_gold', name: 'Rococo Gold', description: 'Portrait' }
  ] }));
  await page.route('**/api/uploads/dog-photo', r => r.fulfill({ json: { upload_id: 'upl_quota',
    validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] } } }));
}

test('quota verification preserves the studio photo, style and existing previews', async ({ page }) => {
  await shell(page);
  let verified = false;
  const starts: any[] = [];
  const image = localUrl('/assets/style-previews/regal-court.jpg');
  await page.route('**/api/previews', r => {
    starts.push(r.request().postDataJSON());
    if (starts.length >= 2 && !verified) return r.fulfill({ status: 401, json: { detail: {
      code: 'verification_required', message: 'Verify your email for more previews.'
    } } });
    return r.fulfill({ json: { preview_set_id: 'ps_quota', status: 'ready', presentation: 'neutral', expected_image_count: 1,
      images: [{ id: 'pi_quota', slot_index: 0, image_url: image, style_key: starts.at(-1).style, render_status: 'ready' }] } });
  });
  await page.route('**/api/auth/start', r => r.fulfill({ json: { status: 'sent' } }));
  await page.route('**/api/auth/verify', r => { verified = true; return r.fulfill({ json: { user_id: 'usr_verified', email: 'buyer@example.com', csrf_token: 'dummy-csrf' } }); });
  await page.goto('/');
  await uploadDogPhoto(page);
  await page.locator('.render-button').click();
  await expect(page.locator('.preview-card img')).toBeVisible();
  await page.getByRole('button', { name: 'Next style' }).click();
  await page.locator('.render-button').click();
  await expect(page.getByRole('heading', { name: 'Verify your email for more previews' })).toBeInViewport();
  const email = page.getByLabel('Email', { exact: true });
  await expect(email).toBeFocused();
  await expect(email).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole('button', { name: 'Send code', exact: true })).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole('button', { name: 'Try again', exact: true })).toHaveCount(0);
  await expect(page.locator('.render-button')).toBeDisabled();
  expect(starts).toHaveLength(2);
  await expect(page.locator('.preview-card img')).toBeVisible();
  await expect(page.locator('.studio-flow')).toHaveAttribute('data-private', '');
  await expect(page.locator('.preview-section')).toHaveAttribute('data-private', '');
  await email.fill('buyer@example.com');
  await page.getByRole('button', { name: 'Send code', exact: true }).click();
  await page.getByLabel('Paste 6-digit code').fill('123456');
  await page.getByRole('button', { name: 'Continue creating', exact: true }).click();
  await expect.poll(() => starts.length).toBe(3);
  expect({ ...starts[2], request_id: null }).toEqual({ ...starts[1], request_id: null });
  expect(starts[2].upload_id).toBe('upl_quota');
  await expect(page.getByRole('heading', { name: 'Verify your email for more previews' })).toHaveCount(0);
});

test('first preview requiring verification brings email into view on desktop', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  await shell(page);
  await page.route('**/api/previews', route => route.fulfill({
    status: 401, json: { detail: { code: 'verification_required' } }
  }));
  await page.goto('/');
  await uploadDogPhoto(page);
  await page.locator('.render-button').click();
  const email = page.getByLabel('Email', { exact: true });
  await expect(email).toBeFocused();
  await expect(email).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole('button', { name: 'Send code' })).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole('button', { name: 'Try again' })).toHaveCount(0);
});

test('order image errors refresh once and never retry forever', async ({ page }) => {
  await shell(page);
  let reads = 0;
  let imageReads = 0;
  await page.route('**/api/orders/ord_refresh*', r => {
    reads++;
    return r.fulfill({ json: { id: 'ord_refresh', product_type: 'digital', payment_status: 'paid', render_status: 'rendered',
      final_render: { image_url: localUrl(`/api/files/final.jpg?expires=${Math.floor(Date.now()/1000)+3600+reads}&signature=${reads}`), format: 'jpeg' }, print_orders: [] } });
  });
  await page.route('**/api/files/final.jpg*', r => { imageReads++; return r.fulfill({ status: 403, body: 'expired' }); });
  await page.goto('/order-success/ord_refresh?access_token=dummy-private-token');
  await expect.poll(() => imageReads).toBe(2);
  await page.waitForTimeout(750);
  expect(reads).toBe(2);
  expect(imageReads).toBe(2);
  await expect(page.locator('main')).toHaveAttribute('data-private', '');
});

test('gallery refreshes a failed thumbnail with a fresh signed URL', async ({ page }) => {
  await shell(page);
  let reads = 0;
  await page.route('**/api/gallery', r => {
    reads++;
    return r.fulfill({ json: [{ order: { id: 'ord_gallery_refresh', payment_status: 'paid', render_status: 'rendered', product_type: 'digital',
      final_render: { image_url: localUrl('/assets/style-previews/regal-court.jpg') } },
      gallery_thumbnail_url: localUrl(`/api/files/thumb.jpg?expires=${Math.floor(Date.now()/1000)+3600+reads}&signature=${reads}`),
      gallery_image_kind: 'final_thumbnail', style_key: 'renaissance_noble' }] });
  });
  await page.route('**/api/files/thumb.jpg*', r => new URL(r.request().url()).searchParams.get('signature') === '1'
    ? r.fulfill({ status: 403, body: 'expired' }) : r.fulfill({ contentType: 'image/jpeg', path: stylePreviewPath('regal-court.jpg') }));
  await page.goto('/gallery');
  const image = page.getByAltText('Purchased unwatermarked dog portrait');
  await expect(image).toBeVisible();
  await expect(image).toHaveAttribute('src', /signature=2/);
  await expect.poll(() => image.evaluate((el: HTMLImageElement) => el.naturalWidth)).toBeGreaterThan(0);
  expect(reads).toBe(2);
});
