import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { expectImagesLoaded, expectUrlReturnsImage, localUrl, uploadDogPhoto } from './helpers';

test.describe('100% promo checkout flow', () => {
  test('unlocks HD after a simulated Stripe no-payment-required checkout return', async ({ page, request }) => {
    const previewUrls = [
      localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png'),
      localUrl('/assets/style-previews/rococo-gold.png'),
      localUrl('/assets/style-previews/naval-commander.png')
    ];
    const finalUrl = localUrl('/assets/style-previews/baroque-red.jpg');
    const orderId = 'ord_promo_100_e2e';
    const accessToken = 'order-only-token';
    let verified = false;
    const checkoutRequests: unknown[] = [];
    let orderRequests = 0;
    let galleryRequested = false;
    let authStartRequests = 0;

    await page.route('**/api/**', async (route) => {
      const apiRequest = route.request();
      const url = new URL(apiRequest.url());
      const path = url.pathname;
      const method = apiRequest.method();

      if (path === '/api/auth/start') {
        authStartRequests += 1;
        await route.fulfill({ json: { status: 'sent' } });
        return;
      }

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
            upload_id: 'upl_promo_100_e2e',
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
            preview_set_id: 'ps_promo_100_e2e',
            status: 'ready',
            presentation: 'neutral',
            images: previewUrls.map((imageUrl, index) => ({
              id: `pi_promo_${index}`,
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
        checkoutRequests.push(apiRequest.postDataJSON());
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            order_id: orderId,
            checkout_url: `/order-success/${orderId}?access_token=${accessToken}`,
            payment_status: 'pending'
          })
        });
        return;
      }

      if (path === `/api/orders/${orderId}` && method === 'GET') {
        orderRequests += 1;
        const ready = orderRequests > 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            id: orderId,
            product_type: 'digital',
            payment_status: 'paid',
            render_status: ready ? 'rendered' : 'rendering',
            checkout_url: '',
            created_at: '2026-04-27T00:00:00Z',
            final_render: ready
              ? {
                  image_url: finalUrl,
                  format: 'jpeg',
                  width: 1024,
                  height: 1536
                }
              : null
          })
        });
        return;
      }

      if (path === '/api/auth/verify') {
        verified = true;
        await route.fulfill({ json: { user_id: 'usr_promo', email: 'buyer@example.com', csrf_token: 'test' } });
        return;
      }
      if (path === '/api/gallery' && method === 'GET') {
        if (!verified) { await route.fulfill({ status: 401, json: { detail: 'Authentication required' } }); return; }
        galleryRequested = true;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([
            {
              order: {
                id: orderId,
                product_type: 'digital',
                payment_status: 'paid',
                render_status: 'rendered',
                checkout_url: '',
                created_at: '2026-04-27T00:00:00Z',
                final_render: {
                  image_url: finalUrl,
                  format: 'jpeg',
                  width: 1024,
                  height: 1536
                }
              },
              preview_image_url: previewUrls[0],
              gallery_thumbnail_url: finalUrl,
              gallery_image_kind: 'final_thumbnail',
              style_key: 'renaissance_noble'
            }
          ])
        });
        return;
      }

      await route.fallback();
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await expect(page.locator('.render-summary-line')).toContainText('Renaissance Noble');

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 3);

    await page.getByRole('button', { name: 'Get HD Digital — $9.99' }).click();
    await expect(page.getByRole('heading', { name: 'Unlock HD portrait' })).toHaveCount(0);
    await expect(page.getByLabel('Email')).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/order-success/${orderId}\\?access_token=${accessToken}`));
    expect(checkoutRequests).toEqual([{ preview_image_id: 'pi_promo_0' }]);
    expect(authStartRequests).toBe(0);

    await expect(page.getByRole('heading', { name: 'Preparing your clean portrait file.' })).toBeVisible();
    const downloadLink = page.getByRole('link', { name: 'Download HD portrait' });
    await expect(downloadLink).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    await expectUrlReturnsImage(request, (await downloadLink.getAttribute('href'))!);
    expect(orderRequests).toBeGreaterThanOrEqual(2);

    await page.getByRole('link', { name: 'Open gallery' }).click();
    await expect(page.getByRole('heading', { name: 'Account gallery' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Sign in to view your portraits' })).toBeVisible();
    await page.getByLabel('Email', { exact: true }).fill('buyer@example.com');
    await page.getByRole('button', { name: 'Send code', exact: true }).click();
    await page.getByLabel('Paste 6-digit code').fill('123456');
    await page.getByRole('button', { name: 'Open gallery', exact: true }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 1);
    await expect(page.getByAltText('Purchased unwatermarked dog portrait')).toBeVisible();
    expect(galleryRequested).toBe(true);
    expect(authStartRequests).toBe(1);
  });
});
