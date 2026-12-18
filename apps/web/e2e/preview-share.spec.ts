import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { expectImagesLoaded, localOrigin, localUrl, uploadDogPhoto } from './helpers';

const printPackageOptions = [
  {
    sku: 'poster_8x12',
    title: 'Printed poster',
    size_label: '8x12 in.',
    retail_price_label: '$39.99',
    charged_price_label: '$39.99',
    hd_credit_label: '$0.00'
  },
  {
    sku: 'poster_12x18',
    title: 'Printed poster',
    size_label: '12x18 in.',
    retail_price_label: '$49.99',
    charged_price_label: '$49.99',
    hd_credit_label: '$0.00'
  },
  {
    sku: 'poster_16x24',
    title: 'Printed poster',
    size_label: '16x24 in.',
    retail_price_label: '$59.99',
    charged_price_label: '$59.99',
    hd_credit_label: '$0.00'
  }
];

test.describe('preview sharing', () => {
  test('keeps the preview purchase panel inside mobile tablet and desktop viewports', async ({ page }) => {
    const imageUrls = [
      localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png'),
      localUrl('/assets/style-previews/rococo-gold.png'),
      localUrl('/assets/style-previews/baroque-red.jpg')
    ];

    for (const viewport of [
      { width: 390, height: 844 },
      { width: 820, height: 1180 },
      { width: 1366, height: 900 }
    ]) {
      await page.setViewportSize(viewport);
      await page.route('**/api/config/public', async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
        });
      });
      await page.route('**/api/styles', async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify([
            { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
          ])
        });
      });
      await page.route('**/api/uploads/dog-photo', async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            upload_id: `upl_layout_${viewport.width}`,
            validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
          })
        });
      });
      await page.route('**/api/previews', async (route) => {
        if (route.request().method() !== 'POST') {
          await route.fallback();
          return;
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: `ps_layout_${viewport.width}`,
            status: 'ready',
            presentation: 'neutral',
            expected_image_count: 3,
            images: imageUrls.map((imageUrl, index) => ({
              id: `pi_layout_${viewport.width}_${index}`,
              style_key: 'renaissance_noble',
              slot_index: index,
              image_url: imageUrl,
              selected: index === 0
            }))
          })
        });
      });

      await page.goto('/');
      await uploadDogPhoto(page);
      await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
      await expectImagesLoaded(page.locator('.preview-card img'), 3);

      const metrics = await page.evaluate(() => {
        const panel = document.querySelector('.purchase-panel')?.getBoundingClientRect();
        const frame = document.querySelector('.selected-preview-frame')?.getBoundingClientRect();
        const selected = document.querySelector('.print-package-sizes button[aria-pressed="true"]') as HTMLElement | null;
        const badgeOverlaps = Array.from(document.querySelectorAll('.print-package-sizes button')).some((button) => {
          const badge = button.querySelector('.print-package-badge')?.getBoundingClientRect();
          const price = button.querySelector('strong')?.getBoundingClientRect();
          if (!badge || !price) {
            return false;
          }
          return badge.left < price.right && badge.right > price.left && badge.top < price.bottom && badge.bottom > price.top;
        });
        return {
          viewportWidth: window.innerWidth,
          scrollWidth: document.documentElement.scrollWidth,
          panelRight: panel?.right ?? 0,
          frameRight: frame?.right ?? 0,
          selectedSkuText: selected?.textContent ?? '',
          selectedBorderWidth: selected ? Number.parseFloat(getComputedStyle(selected).borderLeftWidth) : 0,
          selectedBoxShadow: selected ? getComputedStyle(selected).boxShadow : 'none',
          badgeOverlaps
        };
      });
      expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.viewportWidth + 1);
      expect(metrics.panelRight).toBeLessThanOrEqual(metrics.viewportWidth + 1);
      expect(metrics.frameRight).toBeLessThanOrEqual(metrics.viewportWidth + 1);
      expect(metrics.selectedSkuText).toContain('12x18 in.');
      expect(metrics.selectedBorderWidth).toBeGreaterThanOrEqual(2);
      expect(metrics.selectedBoxShadow).not.toBe('none');
      expect(metrics.badgeOverlaps).toBe(false);

      await page.unrouteAll({ behavior: 'ignoreErrors' });
    }
  });

  test('creates a public share link with fallback actions and disables stale preview sharing', async ({ page, context }) => {
    await context.grantPermissions(['clipboard-read', 'clipboard-write']);
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'share', {
        configurable: true,
        value: undefined
      });
    });
    const imageUrls = [
      localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png'),
      localUrl('/assets/style-previews/rococo-gold.png'),
      localUrl('/assets/style-previews/baroque-red.jpg')
    ];

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' },
          { key: 'baroque_red', name: 'Baroque Red', description: 'Crimson old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_share_fallback',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: 'ps_share_fallback',
          status: 'ready',
          presentation: 'neutral',
          expected_image_count: 3,
          images: imageUrls.map((imageUrl, index) => ({
            id: `pi_share_fallback_${index}`,
            style_key: 'renaissance_noble',
            slot_index: index,
            image_url: imageUrl,
            selected: index === 0
          }))
        })
      });
    });
    await page.route('**/api/previews/images/pi_share_fallback_0/share', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          share_id: 'shr_share_fallback',
          preview_image_id: 'pi_share_fallback_0',
          share_url: localUrl('/s/share-fallback'),
          image_url: '/api/share/share-fallback/image'
        })
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);

    const previewResponse = page.waitForResponse(
      (response) => response.url().includes('/api/previews') && response.request().method() === 'POST' && response.status() === 200,
      { timeout: 180_000 }
    );
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await previewResponse;
    await expectImagesLoaded(page.locator('.preview-card img'), 3);

    const shareResponse = page.waitForResponse(
      (response) => response.url().includes('/api/previews/images/') && response.url().endsWith('/share') && response.status() === 200,
      { timeout: 30_000 }
    );
    const firstCard = page.locator('.preview-card').first();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeVisible();
    await page.getByRole('button', { name: 'Share free preview' }).click();
    const sharePayload = await (await shareResponse).json();

    await expect(page.getByRole('heading', { name: 'Unlock HD portrait' })).toHaveCount(0);
    await expect(firstCard.getByLabel('Share link')).toHaveCount(0);
    expect(sharePayload.image_url).toContain('/api/share/');
    await expect(page.getByText('Image sharing is not available in this browser.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Share image' })).toHaveCount(0);
    await expect(firstCard.getByRole('link', { name: 'WhatsApp' })).toHaveCount(0);
    await expect(firstCard.getByRole('link', { name: 'Facebook' })).toHaveCount(0);
    await expect(firstCard.getByRole('link', { name: 'X' })).toHaveCount(0);
    await expect(firstCard.getByRole('link', { name: 'Email' })).toHaveCount(0);
    await expect(firstCard.getByRole('button', { name: 'Copy link' })).toHaveCount(0);

    await page.getByRole('button', { name: 'Next style' }).click();
    await expect(page.getByText('Your choices changed. Create updated previews before choosing one.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' })).toBeDisabled();
  });

  test('refreshes stale signed preview image URLs when local preview images fail to load', async ({ page }) => {
    const staleUrl = localUrl('/missing-stale-preview.jpg');
    const freshUrl = localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png');
    let refreshRequests = 0;

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_refresh_stale_preview',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/missing-stale-preview.jpg', async (route) => {
      await route.fulfill({ status: 404, body: '' });
    });
    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      if (request.method() === 'GET' && request.url().includes('/api/previews/ps_refresh_stale_preview')) {
        refreshRequests += 1;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_refresh_stale_preview',
            status: 'ready',
            presentation: 'neutral',
            expected_image_count: 1,
            images: [{ id: 'pi_refresh_stale_preview', style_key: 'renaissance_noble', slot_index: 0, image_url: freshUrl, selected: true }]
          })
        });
        return;
      }
      if (request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_refresh_stale_preview',
            status: 'ready',
            presentation: 'neutral',
            expected_image_count: 1,
            images: [{ id: 'pi_refresh_stale_preview', style_key: 'renaissance_noble', slot_index: 0, image_url: staleUrl, selected: true }]
          })
        });
        return;
      }
      await route.fallback();
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();

    await expect.poll(() => refreshRequests).toBeGreaterThan(0);
    await expectImagesLoaded(page.locator('.selected-preview-frame img'), 1);
    await expect(page.locator('.selected-preview-frame img')).toHaveAttribute('src', freshUrl);
  });

  test('loads local API file preview URLs through the same-origin dev proxy', async ({ page }) => {
    const apiFileUrl = 'http://localhost:8010/api/files/previews/ps_local_proxy/slot-0-watermarked.jpg?expires=1779819999&signature=local';
    const requestedImageUrls: string[] = [];

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_local_proxy_preview',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: 'ps_local_proxy',
          status: 'ready',
          presentation: 'neutral',
          expected_image_count: 1,
          images: [{ id: 'pi_local_proxy', style_key: 'renaissance_noble', slot_index: 0, image_url: apiFileUrl, selected: true }]
        })
      });
    });
    await page.route('**/api/files/previews/ps_local_proxy/slot-0-watermarked.jpg?**', async (route) => {
      requestedImageUrls.push(route.request().url());
      await route.fulfill({
        status: 200,
        contentType: 'image/jpeg',
        path: 'src/assets/style-previews/renaissance-noble-golden-retriever.png'
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.selected-preview-frame img'), 1);

    expect(requestedImageUrls.length).toBeGreaterThan(0);
    expect(requestedImageUrls[0]).toContain(`${localOrigin()}/api/files/previews/ps_local_proxy/`);
  });

  test('starts one-step print package checkout from the selected preview', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png');
    let checkoutPayload: Record<string, unknown> | null = null;

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_print_package',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: 'ps_print_package',
          status: 'ready',
          presentation: 'neutral',
          expected_image_count: 1,
          images: [{ id: 'pi_print_package', style_key: 'renaissance_noble', slot_index: 0, image_url: imageUrl, selected: true }]
        })
      });
    });
    await page.route('**/api/previews/images/pi_print_package/select', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ preview_image_id: 'pi_print_package', status: 'selected' })
      });
    });
    await page.route('**/api/checkout/print', async (route) => {
      checkoutPayload = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: 'ord_print_package',
          print_order_id: 'po_print_package',
          checkout_url: '/order-success/ord_print_package?print_order_id=po_print_package',
          payment_status: 'pending'
        })
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 1);
    await expect(page.getByRole('heading', { name: 'Choose your portrait package' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Paper Print Package' })).toBeVisible();
    await expect(page.getByText('Printed poster with the clean HD download included.')).toBeVisible();
    await expect(page.getByText('from $39.99', { exact: true })).toBeVisible();
    await expect(page.getByText('Clean HD download included', { exact: true })).toBeVisible();
    await expect(page.getByText('Most Popular', { exact: true })).toBeVisible();
    await expect(page.getByText('Best Value', { exact: true })).toBeVisible();

    const policyLink = page.getByRole('link', { name: 'Custom Portrait & Remake Policy' });
    await expect(policyLink).toHaveAttribute('href', '/remake-policy');
    await expect(policyLink).toHaveAttribute('target', '_blank');
    await expect(policyLink).toHaveAttribute('rel', 'noopener noreferrer');
    await expect(policyLink).toHaveCSS('color', 'rgb(127, 153, 221)');
    const [policyPage] = await Promise.all([page.waitForEvent('popup'), policyLink.click()]);
    await expect(policyPage).toHaveURL(/\/remake-policy$/);
    await policyPage.close();

    const defaultPackage = page.locator('.print-package-sizes button[aria-pressed="true"]');
    await expect(defaultPackage).toHaveAttribute('aria-pressed', 'true');
    await expect(defaultPackage).toContainText('$49.99');
    await expect(page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' })).toBeVisible();

    await page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' }).click();

    expect(checkoutPayload).toEqual({ preview_image_id: 'pi_print_package', sku: 'poster_12x18' });
    await expect(page).toHaveURL(/\/order-success\/ord_print_package\?print_order_id=po_print_package/);
  });

  test('opens local dev print checkout through the app proxy instead of direct API origin', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png');
    const devCheckoutPath = '/api/checkout/dev/print/po_local_dev_print?token=local-dev-token';

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api', print_package_options: printPackageOptions })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_local_dev_print',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: 'ps_local_dev_print',
          status: 'ready',
          presentation: 'neutral',
          expected_image_count: 1,
          images: [{ id: 'pi_local_dev_print', style_key: 'renaissance_noble', slot_index: 0, image_url: imageUrl, selected: true }]
        })
      });
    });
    await page.route('**/api/previews/images/pi_local_dev_print/select', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ preview_image_id: 'pi_local_dev_print', status: 'selected' })
      });
    });
    await page.route('**/api/checkout/print', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: 'ord_local_dev_print',
          print_order_id: 'po_local_dev_print',
          checkout_url: `http://localhost:8010${devCheckoutPath}`,
          payment_status: 'pending'
        })
      });
    });
    await page.route(`**${devCheckoutPath}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'text/html',
        body: '<!doctype html><title>Fake Print Checkout</title><h1>Fake Print Checkout</h1>'
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 1);
    await page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' }).click();

    await expect(page).toHaveURL(localUrl(devCheckoutPath));
    await expect(page.getByRole('heading', { name: 'Fake Print Checkout' })).toBeVisible();
  });

  test('uses native file sharing when the browser supports image files', async ({ page }) => {
    await page.addInitScript(() => {
      window.sharedPayloads = [];
      Object.defineProperty(navigator, 'canShare', {
        configurable: true,
        value: (data: ShareData) => Array.isArray(data.files) && data.files.length === 1
      });
      Object.defineProperty(navigator, 'share', {
        configurable: true,
        value: async (data: ShareData) => {
          window.sharedPayloads.push({
            hasFile: Array.isArray(data.files) && data.files.length === 1,
            fileName: data.files?.[0]?.name,
            text: data.text
          });
        }
      });
    });

    const imageUrl = localUrl('/assets/style-previews/renaissance-noble-golden-retriever.png');
    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/styles', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          { key: 'renaissance_noble', name: 'Renaissance Noble', description: 'Old-master portrait mood.' }
        ])
      });
    });
    await page.route('**/api/uploads/dog-photo', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          upload_id: 'upl_file_share',
          validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 95, face_visible: true, reasons: [] }
        })
      });
    });
    await page.route('**/api/previews', async (route) => {
      if (route.request().method() !== 'POST') {
        await route.fallback();
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: 'ps_file_share',
          status: 'ready',
          presentation: 'neutral',
          images: [{ id: 'pi_file_share', style_key: 'renaissance_noble', slot_index: 0, image_url: imageUrl, selected: true }]
        })
      });
    });
    await page.route('**/api/previews/images/pi_file_share/share', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          share_id: 'shr_file_share',
          preview_image_id: 'pi_file_share',
          share_url: localUrl('/s/file-share'),
          image_url: imageUrl
        })
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
    await expectImagesLoaded(page.locator('.preview-card img'), 1);
    await page.getByRole('button', { name: 'Share free preview' }).click();

    await expect
      .poll(() =>
        page.evaluate(() => window.sharedPayloads)
      )
      .toEqual([
        {
          hasFile: true,
          fileName: 'dog-portrait-preview.jpg',
          text: `Try your own dog portrait: ${localOrigin()}`
        }
      ]);
  });
});
