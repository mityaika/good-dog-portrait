import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { localOrigin, localUrl, stylePreviewPath } from './helpers';

test.describe('order success progress', () => {
  test('shows the ready state immediately when speculative HD is already rendered', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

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
    await page.route('**/api/orders/ord_ready_e2e', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_ready_e2e',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: 'rendered',
          checkout_url: '',
          created_at: '2026-04-29T00:00:00Z',
          final_render: {
            image_url: imageUrl,
            format: 'jpeg',
            width: 1024,
            height: 1536
          }
        })
      });
    });
    await page.route('**/api/orders/ord_ready_e2e/final/share-file', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'image/jpeg',
        body: 'fake-paid-image'
      });
    });

    await page.goto('/order-success/ord_ready_e2e');
    await expect(page.getByText('HD Digital · $9.99')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download HD portrait' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Share' })).toBeVisible();
    await expect(page.locator('.spinner')).toHaveCount(0);

    await page.getByRole('button', { name: 'Share' }).click();
    await expect
      .poll(() =>
        page.evaluate(() => window.sharedPayloads)
      )
      .toEqual([
        {
          hasFile: true,
          fileName: 'dog-portrait-ord_ready_e2e.jpg',
          text: `My dog portrait from ${localOrigin()}`
        }
      ]);
  });

  test('polls until the HD portrait download is available', async ({ page }) => {
    let requests = 0;
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

    await page.route('**/api/orders/ord_async_e2e', async (route) => {
      requests += 1;
      const ready = requests >= 2;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_async_e2e',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: ready ? 'rendered' : 'rendering',
          checkout_url: '',
          created_at: '2026-04-27T00:00:00Z',
          preview_image_url: imageUrl,
          final_render: ready
            ? {
                image_url: imageUrl,
                format: 'jpeg',
                width: 1024,
                height: 1536
              }
            : null
        })
      });
    });

    await page.goto('/order-success/ord_async_e2e');
    await expect(page.getByRole('heading', { name: 'Preparing your clean portrait file.' })).toBeVisible();
    await expect(page.getByText('Studio in progress')).toBeVisible();
    await expect(page.getByText('Preparing your selected portrait...')).toBeVisible();
    await expect(page.getByAltText('Selected preview while clean portrait file is prepared')).toBeVisible();
    await expect(page.getByText('The selected preview guides the high-quality HD and print render.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download HD portrait' })).toBeVisible();
    await expect(page.getByAltText('Unwatermarked HD dog portrait')).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    expect(requests).toBeGreaterThanOrEqual(2);
  });

  test('keeps polling after the long-render warning', async ({ page }) => {
    let requests = 0;
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

    await page.clock.install({ time: new Date('2026-04-28T17:00:00Z') });
    await page.route('**/api/orders/ord_slow_e2e', async (route) => {
      requests += 1;
      const ready = requests >= 3;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_slow_e2e',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: ready ? 'rendered' : 'rendering',
          checkout_url: '',
          created_at: '2026-04-27T00:00:00Z',
          final_render: ready
            ? {
                image_url: imageUrl,
                format: 'jpeg',
                width: 1024,
                height: 1536
              }
            : null
        })
      });
    });

    await page.goto('/order-success/ord_slow_e2e');
    await expect(page.getByRole('heading', { name: 'Preparing your clean portrait file.' })).toBeVisible();

    await page.clock.fastForward(361_000);
    await expect(page.getByText('The HD portrait is taking longer than expected.')).toBeVisible();

    await page.clock.fastForward(10_000);
    await expect(page.getByRole('link', { name: 'Download HD portrait' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    expect(requests).toBeGreaterThanOrEqual(3);
  });

  test('shows a clear message when HD rendering fails', async ({ page }) => {
    await page.route('**/api/orders/ord_failed_e2e', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_failed_e2e',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: 'failed',
          checkout_url: '',
          created_at: '2026-04-27T00:00:00Z',
          final_render: null
        })
      });
    });

    await page.goto('/order-success/ord_failed_e2e');
    await expect(page.getByRole('heading', { name: 'We could not finish the HD portrait.' })).toBeVisible();
    await expect(page.getByText('The HD portrait could not be finished.')).toBeVisible();
    await expect(page.locator('.spinner')).toHaveCount(0);
  });

  test('shows manual support when a rendered order has no valid final image', async ({ page }) => {
    await page.route('**/api/orders/ord_review_e2e', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_review_e2e',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: 'rendered',
          checkout_url: '',
          created_at: '2026-04-27T00:00:00Z',
          final_render: null
        })
      });
    });

    await page.goto('/order-success/ord_review_e2e');
    await expect(page.getByRole('heading', { name: 'This portrait needs review.' })).toBeVisible();
    await expect(page.getByText('This portrait needs manual review.')).toBeVisible();
    await expect(page.locator('.spinner')).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Download HD portrait' })).toHaveCount(0);
  });

  test('shows payment confirmation state before Stripe webhook arrives', async ({ page }) => {
    await page.route('**/api/orders/ord_pending_payment_e2e', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_pending_payment_e2e',
          product_type: 'digital',
          payment_status: 'pending',
          render_status: 'not_started',
          checkout_url: localUrl('/api/checkout/dev/ord_pending_payment_e2e'),
          created_at: '2026-04-27T00:00:00Z',
          final_render: null
        })
      });
    });

    await page.goto('/order-success/ord_pending_payment_e2e');
    await expect(page.getByRole('heading', { name: 'Confirming your payment.' })).toBeVisible();
    await expect(page.getByText('Waiting for secure payment confirmation...')).toBeVisible();
    await expect(page.getByText('We’ll email the HD link to the address from Stripe Checkout.')).toHaveCount(0);
  });

  test('shows print options for rendered portraits', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');
    const printRequests: Array<Record<string, unknown>> = [];

    await page.route('**/api/orders/ord_print_ready**', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_print_ready',
          product_type: 'digital',
          payment_status: 'paid',
          render_status: 'rendered',
          checkout_url: '',
          created_at: '2026-05-01T00:00:00Z',
          final_render: {
            image_url: imageUrl,
            format: 'jpeg',
            width: 1024,
            height: 1536
          },
          print_options: [
            {
              sku: 'poster_12x18',
              title: 'Printed poster',
              size_label: '12x18 in.',
              retail_price_label: '$49.99',
              charged_price_label: '$40.00',
              hd_credit_label: '$9.99'
            }
          ]
        })
      });
    });
    await page.route('**/api/checkout/print', async (route) => {
      printRequests.push(route.request().postDataJSON() as Record<string, unknown>);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: 'ord_print_ready',
          print_order_id: 'po_new',
          checkout_url: '/order-success/ord_print_ready?print_order_id=po_new',
          payment_status: 'pending'
        })
      });
    });

    await page.goto('/order-success/ord_print_ready?session_id=cs_print_ready');
    await expect(page.getByRole('heading', { name: 'Your HD portrait is ready.' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Order a paper print' })).toBeVisible();
    await expect(page.getByText('Choose a matte paper size for your finished portrait.')).toBeVisible();
    await expect(page.getByText('not refundable once production begins, except where required by law')).toBeVisible();
    await expect(page.getByText('corrected remake or other required remedy')).toBeVisible();
    await expect(page.getByRole('button', { name: /Order 12x18 in\. print for \$40\.00/ })).toBeVisible();

    await page.getByRole('button', { name: /Order 12x18 in\. print for \$40\.00/ }).click();

    expect(printRequests).toEqual([{ order_id: 'ord_print_ready', sku: 'poster_12x18', session_id: 'cs_print_ready' }]);
    await expect(page).toHaveURL(/\/order-success\/ord_print_ready\?print_order_id=po_new/);
  });

  test('keeps print proof stable while polling refreshes signed URLs', async ({ page }) => {
    let orderRequests = 0;
    const proofRequestUrls: string[] = [];
    let releaseProof!: () => void;
    const proofReady = new Promise<void>((resolve) => {
      releaseProof = resolve;
    });
    const previewUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

    await page.route('**/api/orders/ord_print_blink', async (route) => {
      orderRequests += 1;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'ord_print_blink',
          product_type: 'print',
          payment_status: 'paid',
          render_status: 'rendering',
          checkout_url: '',
          created_at: '2026-05-26T00:00:00Z',
          preview_image_url: previewUrl,
          final_render: null,
          print_orders: [
            {
              id: 'po_print_blink',
              sku: 'poster_16x24',
              title: 'Printed poster',
              size_label: '16x24 in.',
              payment_status: 'paid',
              status: 'draft',
              retail_price_label: '$59.99',
              charged_price_label: '$59.99',
              shipping_method_name: 'Flat Rate',
              shipping_delivery_label: 'arrives Jun 3-5',
              print_proof_url: `http://localhost:8010/api/files/prints/proofs/po_print_blink.jpg?expires=${Math.floor(Date.now() / 1000) + 3600 + orderRequests}&signature=s${orderRequests}`,
              created_at: '2026-05-26T00:00:00Z'
            }
          ]
        })
      });
    });
    await page.route('**/api/files/prints/proofs/po_print_blink.jpg**', async (route) => {
      proofRequestUrls.push(route.request().url());
      await proofReady;
      await route.fulfill({
        status: 200,
        contentType: 'image/jpeg',
        path: stylePreviewPath('golden-retriever-renaissance-noble.jpg')
      });
    });

    await page.goto('/order-success/ord_print_blink', { waitUntil: 'domcontentloaded' });

    const proof = page.getByAltText('Print proof for 16x24 in.');
    await expect(page.getByText('Preparing proof')).toBeVisible();
    releaseProof();
    await expect(proof).toBeVisible();
    await expect(proof).toHaveClass(/loaded/);
    await expect(page.getByText('Poster proof prepared')).toBeVisible();
    const firstProofSrc = await proof.getAttribute('src');
    const proofElement = await proof.elementHandle();

    await expect.poll(() => orderRequests).toBeGreaterThanOrEqual(2);
    await expect(proof).toHaveAttribute('src', firstProofSrc ?? '');
    expect(await proofElement?.evaluate((node) => node.isConnected)).toBe(true);
    expect(new Set(proofRequestUrls).size).toBe(1);
  });
});
