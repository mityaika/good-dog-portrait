import { expect, Page, Route } from '@playwright/test';
import { test } from './mock-api.fixture';
import { expectImagesLoaded, expectUrlReturnsImage, localOrigin, localUrl, uploadDogPhoto } from './helpers';

const previewAssets = [
  '/assets/style-previews/golden-retriever-renaissance-noble.jpg',
  '/assets/style-previews/german-shepherd-regal-court.jpg',
  '/assets/style-previews/baroque-red.jpg'
];

const printSizes = [
  { sku: 'poster_8x12', label: '8x12 in.', price: '$39.99' },
  { sku: 'poster_12x18', label: '12x18 in.', price: '$49.99' },
  { sku: 'poster_16x24', label: '16x24 in.', price: '$59.99' }
];

function assetUrl(path: string): string {
  return localUrl(path);
}

function previewImage(id: string, slotIndex: number, selected = slotIndex === 0) {
  return {
    id,
    style_key: 'renaissance_noble',
    slot_index: slotIndex,
    image_url: assetUrl(previewAssets[slotIndex % previewAssets.length]),
    selected
  };
}

async function routePublicShell(page: Page): Promise<void> {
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
        public_api_url: 'http://127.0.0.1:4210/api',
        print_package_options: printSizes.map((option) => ({
          sku: option.sku,
          title: 'Printed poster',
          size_label: option.label,
          retail_price_label: option.price,
          charged_price_label: option.price,
          hd_credit_label: '$0.00'
        }))
      })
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
}

async function routeDogUpload(page: Page, uploadId: string): Promise<void> {
  await page.route('**/api/uploads/dog-photo', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        upload_id: uploadId,
        validation: { allowed: true, dog_count: 1, human_count: 0, quality_score: 96, face_visible: true, reasons: [] }
      })
    });
  });
}

async function routeReadyPreviewStudio(page: Page, prefix: string): Promise<void> {
  await routePublicShell(page);
  await routeDogUpload(page, `upl_${prefix}`);
  await page.route('**/api/previews**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/api/previews' && request.method() === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          preview_set_id: `ps_${prefix}`,
          status: 'ready',
          presentation: 'neutral',
          expected_image_count: 3,
          images: [0, 1, 2].map((slot) => previewImage(`pi_${prefix}_${slot}`, slot, slot === 0))
        })
      });
      return;
    }
    await route.fallback();
  });
  await page.route(`**/api/previews/images/pi_${prefix}_*/select`, async (route) => {
    const previewImageId = route.request().url().match(/\/images\/([^/]+)\/select/)?.[1] ?? `pi_${prefix}_0`;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ preview_image_id: previewImageId, status: 'selected' })
    });
  });
}

async function openReadyStudio(page: Page, prefix: string): Promise<void> {
  await page.goto('/');
  await uploadDogPhoto(page);
  await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();
  await expectImagesLoaded(page.locator('.preview-thumb-card img'), 3);
  await expect(page.getByRole('heading', { name: 'Choose your portrait package' })).toBeVisible();
}

function fakePrintCheckoutHtml(printOrderId: string, token: string): string {
  const completeUrl = `/api/checkout/dev/print/${printOrderId}/complete`;
  const failUrl = `/api/checkout/dev/print/${printOrderId}/fail`;
  return `<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Local Fake Print Checkout</title>
    <style>
      body {
        box-sizing: border-box;
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        background: #0d0807;
        color: #fff8ed;
        font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        padding: 18px;
      }
      *, *::before, *::after { box-sizing: inherit; }
      main {
        width: min(100%, 640px);
        border: 1px solid #3a2922;
        border-radius: 18px;
        background: #18100e;
        padding: clamp(18px, 5vw, 28px);
      }
      h1 { font-size: clamp(2rem, 10vw, 3.2rem); line-height: 0.95; margin: 0 0 22px; }
      .hint {
        border: 1px solid #3a2922;
        border-radius: 12px;
        color: #d8cabb;
        line-height: 1.45;
        margin: 0 0 18px;
        padding: 12px 14px;
      }
      .fields { display: grid; gap: 12px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
      label { display: grid; gap: 8px; color: #d8cabb; font-weight: 700; }
      input {
        width: 100%;
        min-width: 0;
        border: 1px solid #3a2922;
        border-radius: 12px;
        background: #0f0a09;
        color: #fff8ed;
        font: inherit;
        padding: 14px 16px;
      }
      .actions { display: grid; gap: 10px; margin-top: 18px; }
      button {
        border: 0;
        border-radius: 999px;
        padding: 14px 18px;
        font: inherit;
        font-weight: 900;
        background: #d8ad48;
        color: #0d0807;
      }
      @media (max-width: 700px) {
        body { align-items: start; place-items: start center; }
        .fields { grid-template-columns: 1fr; }
        button { min-height: 54px; width: 100%; }
      }
    </style>
  </head>
  <body>
    <main>
      <h1>Fake Print Checkout</h1>
      <p class="hint">Local test checkout. After payment, the app paints the clean HD file, creates a Printful draft for review, and keeps this order page updated.</p>
      <form action="${completeUrl}" method="get">
        <input type="hidden" name="token" value="${token}">
        <div class="fields">
          <label>Email<input name="email" type="email" value="support@example.com" required></label>
          <label>Name<input name="name" value="Dev Customer" required></label>
          <label>Address 1<input name="line1" value="1 Main St" required></label>
          <label>Address 2<input name="line2" value=""></label>
          <label>City<input name="city" value="Austin" required></label>
          <label>State<input name="state" value="TX" required></label>
          <label>Postal code<input name="postal_code" value="78701" required></label>
          <label>Country<input name="country" value="US" required></label>
          <label>Phone<input name="phone" value="555-0100"></label>
        </div>
        <div class="actions">
          <button type="submit">Complete payment</button>
          <button type="submit" formaction="${failUrl}">Simulate failed payment</button>
        </div>
      </form>
    </main>
  </body>
</html>`;
}

async function fulfillRedirect(route: Route, location: string): Promise<void> {
  await route.fulfill({
    status: 303,
    headers: { location },
    body: ''
  });
}

test.describe('Printful checkout regression', () => {
  test('delivers previews progressively and allows selecting finished previews before the batch is done', async ({ page }) => {
    await page.clock.install({ time: new Date('2026-05-19T12:00:00Z') });
    await routePublicShell(page);
    await routeDogUpload(page, 'upl_progressive_print');

    let previewPolls = 0;
    const selectedIds: string[] = [];
    await page.route('**/api/previews**', async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.pathname === '/api/previews' && request.method() === 'POST') {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_progressive_print',
            status: 'rendering',
            presentation: 'neutral',
            expected_image_count: 3,
            images: []
          })
        });
        return;
      }
      if (url.pathname === '/api/previews/ps_progressive_print' && request.method() === 'GET') {
        previewPolls += 1;
        const imageCount = Math.min(previewPolls, 3);
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            preview_set_id: 'ps_progressive_print',
            status: imageCount === 3 ? 'ready' : 'rendering',
            presentation: 'neutral',
            expected_image_count: 3,
            images: Array.from({ length: imageCount }, (_, slot) => previewImage(`pi_progressive_${slot}`, slot))
          })
        });
        return;
      }
      await route.fallback();
    });
    await page.route('**/api/previews/images/*/select', async (route) => {
      const previewImageId = route.request().url().match(/\/images\/([^/]+)\/select/)?.[1] ?? '';
      selectedIds.push(previewImageId);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ preview_image_id: previewImageId, status: 'selected' })
      });
    });

    await page.goto('/');
    await uploadDogPhoto(page);
    await page.getByLabel('Portrait workflow').getByRole('button', { name: 'Create my free preview' }).click();

    await page.clock.fastForward(2_100);
    await expect(page.locator('.preview-thumb-card img')).toHaveCount(1);
    await expect(page.getByRole('button', { name: 'Share free preview' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Get HD Digital — $9.99' })).toBeEnabled();
    await expect(page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' })).toBeEnabled();
    await expect(page.getByText('First preview is ready. Painting the rest...')).toBeVisible();

    await page.clock.fastForward(2_100);
    await expect(page.locator('.preview-thumb-card img')).toHaveCount(2);
    await page.locator('.preview-thumb-card').nth(1).getByRole('button').click();
    expect(selectedIds).toContain('pi_progressive_1');

    await page.clock.fastForward(2_100);
    await expectImagesLoaded(page.locator('.preview-thumb-card img'), 3);
    await expect(page.getByText('First preview is ready. Painting the rest...')).toHaveCount(0);
  });

  for (const option of printSizes) {
    test(`starts one-step print package checkout for ${option.label}`, async ({ page }) => {
      await page.setViewportSize({ width: 1180, height: 900 });
      const prefix = option.sku;
      const printOrderId = `po_${prefix}`;
      const orderId = `ord_${prefix}`;
      const token = `token_${prefix}`;
      const checkoutRequests: Array<Record<string, unknown>> = [];
      const completeRequests: URL[] = [];

      await routeReadyPreviewStudio(page, prefix);
      await page.route('**/api/checkout/print', async (route) => {
        checkoutRequests.push(route.request().postDataJSON() as Record<string, unknown>);
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            order_id: orderId,
            print_order_id: printOrderId,
            checkout_url: `${localOrigin()}/api/checkout/dev/print/${printOrderId}?token=${token}`,
            payment_status: 'pending'
          })
        });
      });
      await page.route(`**/api/checkout/dev/print/${printOrderId}?token=${token}`, async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'text/html',
          body: fakePrintCheckoutHtml(printOrderId, token)
        });
      });
      await page.route(`**/api/checkout/dev/print/${printOrderId}/complete**`, async (route) => {
        completeRequests.push(new URL(route.request().url()));
        await fulfillRedirect(route, `/order-success/${orderId}?print_order_id=${printOrderId}`);
      });
      await page.route(`**/api/orders/${orderId}`, async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            id: orderId,
            product_type: 'print_package',
            payment_status: 'paid',
            render_status: 'rendered',
            checkout_url: '',
            created_at: '2026-05-19T12:00:00Z',
            final_render: {
              image_url: assetUrl(previewAssets[0]),
              format: 'jpeg',
              width: 1024,
              height: 1536
            },
            print_orders: [
              {
                id: printOrderId,
                sku: option.sku,
                title: 'Printed poster',
                size_label: option.label,
                payment_status: 'paid',
                status: 'draft',
                retail_price_label: option.price,
                charged_price_label: option.price,
                shipping_method_name: 'Flat Rate',
                shipping_delivery_label: 'arrives May 25-27',
                created_at: '2026-05-19T12:01:00Z'
              }
            ]
          })
        });
      });

      await openReadyStudio(page, prefix);
      await page.getByLabel('Print size').getByRole('button').filter({ hasText: option.label }).click();
      await page.getByRole('button', { name: `Order ${option.label} package` }).click();

      expect(checkoutRequests).toEqual([{ preview_image_id: `pi_${prefix}_0`, sku: option.sku }]);
      await expect(page.getByRole('heading', { name: 'Fake Print Checkout' })).toBeVisible();
      await expect(page.getByText('creates a Printful draft for review')).toBeVisible();

      const metrics = await page.evaluate(() => {
        const main = document.querySelector('main')?.getBoundingClientRect();
        const overflowing = Array.from(document.querySelectorAll('input'))
          .filter((input) => input.type !== 'hidden' && input.offsetParent !== null)
          .some((input) => {
          const box = input.getBoundingClientRect();
          return !!main && (box.left < main.left - 1 || box.right > main.right + 1);
          });
        return { scrollWidth: document.documentElement.scrollWidth, viewportWidth: window.innerWidth, overflowing };
      });
      expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.viewportWidth + 1);
      expect(metrics.overflowing).toBe(false);

      await page.getByLabel('Email').fill('support@example.com');
      await page.getByLabel('Name').fill('Dev Customer');
      await page.getByLabel('Address 1').fill('1 Main St');
      await page.getByLabel('City').fill('Austin');
      await page.getByLabel('State').fill('TX');
      await page.getByLabel('Postal code').fill('78701');
      await page.getByLabel('Country').fill('US');
      await page.getByRole('button', { name: 'Complete payment' }).click();

      await expect(page).toHaveURL(new RegExp(`/order-success/${orderId}\\?print_order_id=${printOrderId}`));
      expect(completeRequests).toHaveLength(1);
      expect(completeRequests[0].searchParams.get('email')).toBe('support@example.com');
      expect(completeRequests[0].searchParams.get('line1')).toBe('1 Main St');
      await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
      await expect(page.getByText('Reviewing print')).toBeVisible();
      await expect(page.getByText('Your print order is saved as a Printful draft for review.')).toBeVisible();
      await expect(page.getByText('Flat Rate: arrives May 25-27.')).toBeVisible();
    });
  }

  test('shows HD progress, download, print status, email guidance, and support on order success', async ({
    page,
    request
  }) => {
    await page.clock.install({ time: new Date('2026-05-19T12:00:00Z') });
    await routePublicShell(page);
    const imageUrl = assetUrl(previewAssets[0]);
    let orderRequests = 0;

    await page.route('**/api/orders/ord_print_success', async (route) => {
      orderRequests += 1;
      const ready = orderRequests >= 2;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_print_success',
          product_type: 'print_package',
          payment_status: 'paid',
          render_status: ready ? 'rendered' : 'rendering',
          checkout_url: '',
          created_at: '2026-05-19T12:00:00Z',
          final_render: ready
            ? { image_url: imageUrl, format: 'jpeg', width: 1024, height: 1536 }
            : null,
          print_orders: [
            {
              id: 'po_print_success',
              sku: 'poster_12x18',
              title: 'Printed poster',
              size_label: '12x18 in.',
              payment_status: 'paid',
              status: ready ? 'draft' : 'preparing_asset',
              retail_price_label: '$49.99',
              charged_price_label: '$49.99',
              shipping_method_name: 'Flat Rate',
              shipping_delivery_label: 'arrives May 25-27',
              created_at: '2026-05-19T12:01:00Z'
            }
          ]
        })
      });
    });

    await page.goto('/order-success/ord_print_success');
    await expect(page.getByRole('heading', { name: 'Preparing your clean portrait file.' })).toBeVisible();
    await expect(page.getByText('The selected preview guides the high-quality HD and print render.')).toBeVisible();

    await page.clock.fastForward(2_100);
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    await expect(page.getByAltText('Unwatermarked HD dog portrait')).toBeVisible();
    const downloadUrl = await page.getByRole('link', { name: 'Download HD portrait' }).getAttribute('href');
    expect(downloadUrl).toBeTruthy();
    await expectUrlReturnsImage(request, downloadUrl!);
    await expect(page.getByText('Reviewing print')).toBeVisible();
    await expect(page.getByText('Flat Rate: arrives May 25-27.')).toBeVisible();
    await expect(page.getByText('We email status updates to the checkout address.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Contact support', exact: true })).toBeVisible();
  });

  test('shows paid gallery item with unwatermarked thumbnail, download, share, and print status', async ({
    page,
    request
  }) => {
    await routePublicShell(page);
    const imageUrl = assetUrl(previewAssets[0]);
    const shareRequests: string[] = [];

    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'share', { configurable: true, value: undefined });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_print_gallery_regression',
              product_type: 'print_package',
              payment_status: 'paid',
              render_status: 'rendered',
              checkout_url: '',
              created_at: '2026-05-19T12:00:00Z',
              final_render: { image_url: imageUrl, format: 'jpeg', width: 1024, height: 1536 },
              print_orders: [
                {
                  id: 'po_print_gallery_regression',
                  sku: 'poster_8x12',
                  title: 'Printed poster',
                  size_label: '8x12 in.',
                  payment_status: 'paid',
                  status: 'draft',
                  retail_price_label: '$39.99',
                  charged_price_label: '$39.99',
                  shipping_method_name: 'Flat Rate',
                  shipping_delivery_label: 'arrives May 25-27',
                  created_at: '2026-05-19T12:01:00Z'
                }
              ]
            },
            preview_image_url: imageUrl,
            gallery_thumbnail_url: imageUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'renaissance_noble'
          }
        ])
      });
    });
    await page.route('**/api/orders/ord_print_gallery_regression/final/share-file', async (route) => {
      shareRequests.push(route.request().method());
      await route.fulfill({ status: 200, contentType: 'image/jpeg', body: 'fake-paid-image' });
    });

    await page.goto('/gallery');
    await expect(page.getByRole('heading', { name: 'Account gallery' })).toBeVisible();
    await expect(page.getByAltText('Purchased unwatermarked dog portrait')).toBeVisible();
    const downloadUrl = await page.getByRole('link', { name: 'Download' }).getAttribute('href');
    expect(downloadUrl).toBeTruthy();
    await expectUrlReturnsImage(request, downloadUrl!);
    await expect(page.getByRole('button', { name: 'Share' })).toBeVisible();
    await page.getByRole('button', { name: 'Share' }).click();
    expect(shareRequests).toEqual(['GET']);
    await expect(page.getByText('Reviewing print')).toBeVisible();
    await expect(page.getByText('Print order received.')).toBeVisible();
    await expect(page.getByText('Flat Rate shipping: arrives May 25-27.')).toBeVisible();
  });

  test('handles failed fake print payment without showing a Printful draft and keeps recovery actions', async ({ page }) => {
    const prefix = 'print_failure';
    const printOrderId = 'po_print_failure';
    const orderId = 'ord_print_failure';
    const token = 'token_print_failure';

    await routeReadyPreviewStudio(page, prefix);
    await page.route('**/api/checkout/print', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: orderId,
          print_order_id: printOrderId,
          checkout_url: `${localOrigin()}/api/checkout/dev/print/${printOrderId}?token=${token}`,
          payment_status: 'pending'
        })
      });
    });
    await page.route(`**/api/checkout/dev/print/${printOrderId}?token=${token}`, async (route) => {
      await route.fulfill({ status: 200, contentType: 'text/html', body: fakePrintCheckoutHtml(printOrderId, token) });
    });
    await page.route(`**/api/checkout/dev/print/${printOrderId}/fail**`, async (route) => {
      await fulfillRedirect(route, `/order-success/${orderId}?print_checkout=dev_failed`);
    });
    await page.route(`**/api/orders/${orderId}`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: orderId,
          product_type: 'print_package',
          payment_status: 'failed',
          render_status: 'not_started',
          checkout_url: '',
          created_at: '2026-05-19T12:00:00Z',
          final_render: null,
          print_orders: []
        })
      });
    });

    await openReadyStudio(page, prefix);
    await page.getByRole('button', { name: 'Order 12x18 in. package — $49.99' }).click();
    await expect(page.getByRole('heading', { name: 'Fake Print Checkout' })).toBeVisible();
    await page.getByRole('button', { name: 'Simulate failed payment' }).click();

    await expect(page).toHaveURL(new RegExp(`/order-success/${orderId}\\?print_checkout=dev_failed`));
    await expect(page.getByRole('heading', { name: 'Payment could not be completed.' })).toBeVisible();
    await expect(page.getByText('Payment failed')).toBeVisible();
    await expect(page.getByText('Order confirmed')).toHaveCount(0);
    await expect(page.getByText('Reviewing print')).toHaveCount(0);

    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: orderId,
              product_type: 'print_package',
              payment_status: 'failed',
              render_status: 'not_started',
              checkout_url: '',
              created_at: '2026-05-19T12:00:00Z',
              final_render: null
            },
            preview_image_url: assetUrl(previewAssets[0]),
            gallery_thumbnail_url: null,
            gallery_image_kind: 'payment_failed',
            style_key: 'renaissance_noble',
            can_retry_payment: true,
            can_remove: true
          }
        ])
      });
    });
    await page.goto('/gallery');
    await expect(page.getByText('Payment did not complete. You can retry checkout or remove this item.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry payment' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Remove from gallery' })).toBeVisible();
  });
});
