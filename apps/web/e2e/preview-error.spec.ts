import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { expectImagesLoaded, localUrl, uploadDogPhoto } from './helpers';

test.describe('preview error states', () => {
  test('shows provider retry countdown while polling and then recovers to ready previews', async ({ page }) => {
    await page.clock.install({ time: new Date('2026-05-28T00:00:00Z') });

    const imageUrls = [
      localUrl('/assets/style-previews/rococo-gold.png'),
      localUrl('/assets/style-previews/naval-commander.png'),
      localUrl('/assets/style-previews/baroque-red.jpg')
    ];
    let pollCount = 0;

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
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            key: 'rococo_gold',
            name: 'Rococo Gold',
            description: 'Gold-framed royal portrait mood.'
          }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_provider_retry_e2e',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/api/previews') && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_provider_retry_e2e',
            status: 'rendering',
            presentation: 'neutral',
            expected_image_count: 3,
            error_message: 'Image provider is busy. Retrying preview generation.',
            retry_after_seconds: 2,
            images: []
          })
        });
        return;
      }
      if (path.endsWith('/api/previews/ps_provider_retry_e2e') && request.method() === 'GET') {
        pollCount += 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_provider_retry_e2e',
            status: 'ready',
            presentation: 'neutral',
            expected_image_count: 3,
            images: imageUrls.map((imageUrl, index) => ({
              id: `pi_provider_retry_${index}`,
              style_key: 'rococo_gold',
              slot_index: index,
              image_url: imageUrl,
              selected: index === 0
            }))
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();

    await expect(page.getByRole('heading', { name: 'Creating your preview...' })).toBeVisible();
    await expect(page.locator('.generation-state')).toContainText(
      'The image service is busy. Your preview will retry automatically. Retrying in 2 seconds.'
    );

    await page.clock.fastForward(2_000);

    await expectImagesLoaded(page.locator('.preview-card img'), 3);
    await expect(page.getByRole('heading', { name: 'Pick one preview' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
    expect(pollCount).toBe(1);
  });

  test('polls a queued preview until all preview images are visible', async ({ page }) => {
    await page.goto('/');
    await uploadDogPhoto(page);

    const imageUrls = [
      new URL('/assets/style-previews/rococo-gold.png', page.url()).toString(),
      new URL('/assets/style-previews/naval-commander.png', page.url()).toString(),
      new URL('/assets/style-previews/baroque-red.jpg', page.url()).toString()
    ];
    let pollCount = 0;

    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/api/previews') && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_async_e2e',
            status: 'queued',
            presentation: 'neutral',
            expected_image_count: 3,
            images: []
          })
        });
        return;
      }
      if (path.endsWith('/api/previews/ps_async_e2e') && request.method() === 'GET') {
        pollCount += 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_async_e2e',
            status: pollCount < 3 ? 'rendering' : 'ready',
            presentation: 'neutral',
            expected_image_count: 3,
            images: pollCount < 3
              ? [
                  {
                    id: 'pi_async_0',
                    style_key: 'rococo_gold',
                    slot_index: 0,
                    image_url: imageUrls[0],
                    selected: true
                  }
                ]
              : imageUrls.map((imageUrl, index) => ({
                  id: `pi_async_${index}`,
                  style_key: 'rococo_gold',
                  slot_index: index,
                  image_url: imageUrl,
                  selected: index === 0
                }))
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.getByRole('heading', { name: 'Creating your preview...' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'First preview is ready. Painting the rest...' })).toBeVisible({ timeout: 5_000 });
    await expect(page.locator('.preview-card')).toHaveCount(3);
    await expect(page.locator('.preview-card img')).toHaveCount(1);
    await expect(page.locator('.image-button').first()).toHaveCSS('opacity', '1');
    await expect(page.locator('.preview-card.placeholder')).toHaveCount(2);
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeEnabled();
    await expectImagesLoaded(page.locator('.preview-card img'), 3);
    await expect(page.locator('.preview-card.placeholder')).toHaveCount(0);
    expect(pollCount).toBeGreaterThanOrEqual(2);
  });

  test('shows streaming partial previews before enabling actions for ready images', async ({ page }) => {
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
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            key: 'rococo_gold',
            name: 'Rococo Gold',
            description: 'Gold-framed royal portrait mood.'
          }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_streaming_partial_e2e',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);

    const partialUrl = new URL('/assets/style-previews/rococo-gold.png', page.url()).toString();
    const imageUrls = [
      new URL('/assets/style-previews/naval-commander.png', page.url()).toString(),
      new URL('/assets/style-previews/rococo-azure.png', page.url()).toString(),
      new URL('/assets/style-previews/baroque-red.jpg', page.url()).toString()
    ];
    let pollCount = 0;

    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/api/previews') && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_streaming_partial_e2e',
            status: 'rendering',
            presentation: 'neutral',
            expected_image_count: 3,
            images: []
          })
        });
        return;
      }
      if (path.endsWith('/api/previews/ps_streaming_partial_e2e') && request.method() === 'GET') {
        pollCount += 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_streaming_partial_e2e',
            status: pollCount < 2 ? 'rendering' : 'ready',
            presentation: 'neutral',
            expected_image_count: 3,
            images: pollCount < 2
              ? [
                  {
                    id: 'pi_streaming_partial_0',
                    style_key: 'rococo_gold',
                    slot_index: 0,
                    image_url: partialUrl,
                    selected: false,
                    render_status: 'partial'
                  }
                ]
              : imageUrls.map((imageUrl, index) => ({
                  id: `pi_streaming_ready_${index}`,
                  style_key: 'rococo_gold',
                  slot_index: index,
                  image_url: imageUrl,
                  selected: index === 0,
                  render_status: 'ready'
                }))
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.getByRole('heading', { name: 'First preview is taking shape...' })).toBeVisible({ timeout: 5_000 });
    await expect(page.locator('.preview-card img')).toHaveCount(1);
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeDisabled();

    await expectImagesLoaded(page.locator('.preview-card img'), 3);
    await expect(page.getByRole('heading', { name: 'Pick one preview' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeEnabled();
    expect(pollCount).toBeGreaterThanOrEqual(2);
  });

  test('keeps finished previews usable when later preview slots fail', async ({ page }) => {
    await page.goto('/');
    await uploadDogPhoto(page);

    const imageUrl = new URL('/assets/style-previews/rococo-gold.png', page.url()).toString();
    let pollCount = 0;

    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/api/previews') && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_partial_failed_e2e',
            status: 'queued',
            presentation: 'neutral',
            expected_image_count: 3,
            images: []
          })
        });
        return;
      }
      if (path.endsWith('/api/previews/ps_partial_failed_e2e') && request.method() === 'GET') {
        pollCount += 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_partial_failed_e2e',
            status: pollCount < 2 ? 'rendering' : 'failed',
            presentation: 'neutral',
            expected_image_count: 3,
            error_message: pollCount < 2 ? null : 'Preview rendering failed. Please try again.',
            images: [
              {
                id: 'pi_partial_failed_0',
                style_key: 'rococo_gold',
                slot_index: 0,
                image_url: imageUrl,
                selected: true
              }
            ]
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.getByRole('heading', { name: 'First preview is ready. Painting the rest...' })).toBeVisible({ timeout: 5_000 });
    await expect(page.getByText('Some previews did not finish. You can use the ones shown or try again.')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Your preview needs another try.' })).toHaveCount(0);
    await expect(page.locator('.preview-card')).toHaveCount(1);
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeEnabled();
    await page.getByRole('button', { name: 'Next style' }).click();
    await expect(page.getByText('Your choices changed. Create updated previews before choosing one.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeDisabled();
  });

  test('shows failed preview status near the preview area and allows retry', async ({ page }) => {
    await page.goto('/');
    await uploadDogPhoto(page);

    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/api/previews') && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_failed_e2e',
            status: 'queued',
            presentation: 'neutral',
            expected_image_count: 3,
            images: []
          })
        });
        return;
      }
      if (path.endsWith('/api/previews/ps_failed_e2e') && request.method() === 'GET') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_failed_e2e',
            status: 'failed',
            presentation: 'neutral',
            expected_image_count: 3,
            error_message: 'Preview rendering failed. Please try again.',
            images: []
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.getByRole('heading', { name: 'Your preview needs another try.' })).toBeVisible();
    await expect(page.locator('.generation-state')).toContainText('Your photo is still here');
    await expect(page.locator('.generation-state').getByRole('button', { name: 'Try again' })).toBeEnabled();
    await expect(page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' })).toBeEnabled();
  });

  test('keeps an ambiguous Cloudflare timeout locked and offers status recovery', async ({ page }) => {
    await page.goto('/');
    await uploadDogPhoto(page);

    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 504,
        contentType: 'application/json',
        body: JSON.stringify({
          cloudflare_error: true,
          error_code: 504,
          retry_after: 120,
          title: 'Error 504: Gateway time-out'
        })
      });
    });

    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expect(page.locator('.generation-state')).toContainText('connection was interrupted');
    await expect(page.getByRole('button', { name: 'Check preview status' })).toBeEnabled();
    await expect(page.locator('.render-button')).toBeDisabled();
  });
});
