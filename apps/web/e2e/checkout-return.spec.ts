import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { expectImagesLoaded, localUrl, uploadDogPhoto } from './helpers';

test.describe('checkout return flow', () => {
  test('restores previews and clears secure checkout state after browser back from Stripe', async ({ page }) => {
    const previewUrls = [
      localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png'),
      localUrl('/assets/style-previews/rococo-gold.png'),
      localUrl('/assets/style-previews/naval-commander.png')
    ];

    await page.route('**/api/**', async (route) => {
      const apiRequest = route.request();
      const url = new URL(apiRequest.url());
      const path = url.pathname;
      const method = apiRequest.method();

      if (path === '/api/config/public' && method === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
        });
        return;
      }

      if (path === '/api/styles' && method === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([
            {
              key: 'renaissance_noble',
              name: 'Renaissance Noble',
              description: 'Golden Retriever old-master portrait mood.'
            }
          ])
        });
        return;
      }

      if (path === '/api/uploads/dog-photo' && method === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            upload_id: 'upl_checkout_return_e2e',
            normalized_asset_id: 'asset_normalized',
            face_crop_asset_id: 'asset_crop',
            validation: {
              allowed: true,
              dog_count: 1,
              human_count: 0,
              quality_score: 92,
              face_visible: true,
              reasons: []
            }
          })
        });
        return;
      }

      if (path === '/api/previews' && method === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_checkout_return_e2e',
            status: 'ready',
            presentation: 'neutral',
            images: previewUrls.map((imageUrl, index) => ({
              id: `pi_checkout_return_${index}`,
              style_key: 'renaissance_noble',
              slot_index: index,
              image_url: imageUrl,
              selected: index === 0
            }))
          })
        });
        return;
      }

      if (path.startsWith('/api/previews/images/') && path.endsWith('/select') && method === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ preview_image_id: path.split('/')[4], status: 'selected' })
        });
        return;
      }

      if (path === '/api/checkout/hd' && method === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            order_id: 'ord_checkout_return_e2e',
            checkout_url: 'https://example.com/checkout',
            payment_status: 'pending'
          })
        });
        return;
      }

      await route.fallback();
    });

    // Keep the real cross-origin navigation and Back action entirely offline.
    await page.route('https://example.com/checkout', route =>
      route.fulfill({ contentType: 'text/html', body: '<title>Test checkout</title>' }));
    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 3);

    await page.getByRole('button', { name: 'Get HD Digital — $9.99' }).click();
    await page.waitForURL('https://example.com/checkout', { timeout: 20_000 });

    await page.goBack();

    await expect(page).toHaveURL(/\/$/);
    await expect(page.locator('.busy-overlay')).toHaveCount(0);
    await expect(page.getByRole('heading', { name: 'Pick one preview' })).toBeVisible();
    await expectImagesLoaded(page.locator('.preview-card img'), 3);
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
  });
});
