import { expect } from '@playwright/test';
import { test } from './mock-api.fixture';
import { localUrl } from './helpers';

test.describe('account gallery', () => {
  test('shows the selected preview while a paid HD portrait is still queued', async ({ page }) => {
    const previewUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_queued_gallery',
              product_type: 'digital',
              payment_status: 'paid',
              render_status: 'queued',
              checkout_url: '',
              created_at: '2026-04-29T00:00:00Z',
              final_render: null
            },
            preview_image_url: previewUrl,
            gallery_thumbnail_url: null,
            gallery_image_kind: 'pending',
            style_key: 'renaissance_noble'
          }
        ])
      });
    });

    await page.goto('/gallery');

    await expect(page.getByRole('heading', { name: 'Account gallery' })).toBeVisible();
    await expect(page.getByAltText('Watermarked preview while clean portrait file is preparing')).toBeVisible();
    await expect(page.getByText('Preview shown while the clean portrait file is being prepared.')).toBeVisible();
    await expect(page.getByText('Preparing portrait')).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Share' })).toHaveCount(0);
  });

  test('shows protected paid share next to download for rendered gallery items', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');
    const shareRequests: string[] = [];

    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'share', {
        configurable: true,
        value: undefined
      });
    });
    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_paid_gallery',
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
            },
            preview_image_url: imageUrl,
            gallery_thumbnail_url: imageUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'renaissance_noble'
          }
        ])
      });
    });
    await page.route('**/api/orders/ord_paid_gallery/final/share-file', async (route) => {
      shareRequests.push(route.request().method());
      await route.fulfill({
        status: 200,
        contentType: 'image/jpeg',
        body: 'fake-paid-gallery-image'
      });
    });

    await page.goto('/gallery');

    await expect(page.getByAltText('Purchased unwatermarked dog portrait')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download all' })).toHaveCount(0);
    await page.getByRole('button', { name: 'Share' }).click();

    await expect(page.getByText('Image sharing is not available in this browser. Use Download, then share from your device.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Copy link' })).toHaveCount(0);
    expect(shareRequests).toEqual(['GET']);
  });

  test('shows local-safe placeholders when gallery files are missing', async ({ page }) => {
    const missingGalleryUrl = localUrl('/missing-gallery-image.jpg');

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/missing-gallery-image.jpg', async (route) => {
      await route.fulfill({ status: 404, body: '' });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_missing_local_assets',
              product_type: 'digital',
              payment_status: 'paid',
              render_status: 'rendered',
              checkout_url: '',
              created_at: '2026-05-26T00:00:00Z',
              final_render: {
                image_url: missingGalleryUrl,
                format: 'jpeg',
                width: 1024,
                height: 1536
              },
              print_orders: [
                {
                  id: 'po_missing_local_assets',
                  sku: 'poster_16x24',
                  title: 'Printed poster',
                  size_label: '16x24 in.',
                  payment_status: 'paid',
                  status: 'draft',
                  retail_price_label: '$59.99',
                  charged_price_label: '$59.99',
                  shipping_method_name: 'Flat Rate',
                  shipping_delivery_label: 'arrives Jun 3-5',
                  print_proof_url: '/missing-print-proof.jpg',
                  created_at: '2026-05-26T00:00:00Z'
                }
              ]
            },
            preview_image_url: missingGalleryUrl,
            gallery_thumbnail_url: missingGalleryUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'florentine_ivory'
          }
        ])
      });
    });

    await page.goto('/gallery');

    await expect(page.getByText('Image unavailable locally')).toBeVisible();
    await expect(page.getByText('16x24 in. print order received. Flat Rate shipping: arrives Jun 3-5.')).toBeVisible();
    await expect(page.getByText('Proof unavailable locally')).toHaveCount(0);
    await expect(page.getByText('Poster proof prepared')).toHaveCount(0);
    await expect(page.getByText('Florentine Ivory', { exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download' })).toBeVisible();
  });

  test('shows a top download-all action when multiple rendered portraits are ready', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_paid_gallery_one',
              product_type: 'digital',
              payment_status: 'paid',
              render_status: 'rendered',
              checkout_url: '',
              created_at: '2026-04-29T00:00:00Z',
              final_render: { image_url: imageUrl, format: 'jpeg', width: 1024, height: 1536 }
            },
            preview_image_url: imageUrl,
            gallery_thumbnail_url: imageUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'renaissance_noble'
          },
          {
            order: {
              id: 'ord_paid_gallery_two',
              product_type: 'digital',
              payment_status: 'paid',
              render_status: 'rendered',
              checkout_url: '',
              created_at: '2026-04-28T00:00:00Z',
              final_render: { image_url: imageUrl, format: 'jpeg', width: 1024, height: 1536 }
            },
            preview_image_url: imageUrl,
            gallery_thumbnail_url: imageUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'art_deco'
          }
        ])
      });
    });

    await page.goto('/gallery');

    await expect(page.getByText('2 HD portraits ready')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Download all' })).toHaveAttribute('href', '/api/gallery/downloads.zip');
  });

  test('shows print options and starts print checkout for rendered portraits', async ({ page }) => {
    const imageUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');
    const printRequests: Array<Record<string, unknown>> = [];
    const printOptions = [
      { sku: 'poster_8x12', size: '8x12 in.', retail: '$39.99', charged: '$30.00' },
      { sku: 'poster_12x18', size: '12x18 in.', retail: '$49.99', charged: '$40.00' },
      { sku: 'poster_16x24', size: '16x24 in.', retail: '$59.99', charged: '$50.00' }
    ];

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_print_gallery',
              product_type: 'digital',
              payment_status: 'paid',
              render_status: 'rendered',
              checkout_url: '',
              created_at: '2026-05-01T00:00:00Z',
              final_render: { image_url: imageUrl, format: 'jpeg', width: 1024, height: 1536 },
              print_options: printOptions.map((option) => ({
                sku: option.sku,
                title: 'Printed poster',
                size_label: option.size,
                retail_price_label: option.retail,
                charged_price_label: option.charged,
                hd_credit_label: '$9.99'
              })),
              print_orders: []
            },
            preview_image_url: imageUrl,
            gallery_thumbnail_url: imageUrl,
            gallery_image_kind: 'final_thumbnail',
            style_key: 'renaissance_noble'
          }
        ])
      });
    });
    await page.route('**/api/checkout/print', async (route) => {
      const payload = route.request().postDataJSON() as Record<string, unknown>;
      const sku = String(payload['sku']);
      printRequests.push(payload);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: 'ord_print_gallery',
          print_order_id: `po_${sku}`,
          checkout_url: `/order-success/ord_print_gallery?print_order_id=po_${sku}`,
          payment_status: 'pending'
        })
      });
    });

    for (const option of printOptions) {
      await page.goto('/gallery');
      await expect(page.getByText('Paper prints available for this portrait.')).toBeVisible();
      await expect(page.getByText('not refundable once production begins, except where required by law')).toBeVisible();
      await expect(page.getByText('corrected remake or other required remedy')).toBeVisible();
      const button = page.getByRole('button', {
        name: `Order ${option.size} print for ${option.charged}`
      });
      await expect(button).toBeVisible();
      await button.click();
      await expect(page).toHaveURL(new RegExp(`/order-success/ord_print_gallery\\?print_order_id=po_${option.sku}`));
    }

    expect(printRequests).toEqual(printOptions.map((option) => ({ order_id: 'ord_print_gallery', sku: option.sku })));
  });

  test('shows retry and remove actions for failed payment cards', async ({ page }) => {
    const previewUrl = localUrl('/assets/style-previews/golden-retriever-renaissance-noble.jpg');
    const retryRequests: string[] = [];
    const removeRequests: string[] = [];

    await page.route('**/api/config/public', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ support_email: 'support@example.com', hd_price_label: '$9.99', app_name: 'Good Dog Portrait', brand_name: 'Good Dog Portrait', public_site_url: 'http://127.0.0.1:4210', public_api_url: 'http://127.0.0.1:4210/api' })
      });
    });
    await page.route('**/api/gallery', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            order: {
              id: 'ord_failed_gallery',
              product_type: 'digital',
              payment_status: 'failed',
              render_status: 'not_started',
              checkout_url: '',
              created_at: '2026-04-29T00:00:00Z',
              final_render: null
            },
            preview_image_url: previewUrl,
            gallery_thumbnail_url: null,
            gallery_image_kind: 'payment_failed',
            style_key: 'renaissance_noble',
            can_retry_payment: true,
            can_remove: true
          }
        ])
      });
    });
    await page.route('**/api/orders/ord_failed_gallery/retry-checkout', async (route) => {
      retryRequests.push(route.request().method());
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          order_id: 'ord_retry_gallery',
          checkout_url: '/order-success/ord_retry_gallery?session_id=cs_dev_retry',
          payment_status: 'pending'
        })
      });
    });

    await page.goto('/gallery');

    await expect(page.getByAltText('Watermarked preview for failed payment order')).toBeVisible();
    await expect(page.getByText('Payment did not complete. You can retry checkout or remove this item.')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Retry payment' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Remove from gallery' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Share' })).toHaveCount(0);

    await page.getByRole('button', { name: 'Retry payment' }).click();

    await expect(page).toHaveURL(/\/order-success\/ord_retry_gallery\?session_id=cs_dev_retry/);
    expect(retryRequests).toEqual(['POST']);

    await page.goto('/gallery');
    await page.route('**/api/orders/ord_failed_gallery', async (route) => {
      removeRequests.push(route.request().method());
      await route.fulfill({ status: 204, body: '' });
    });

    await page.getByRole('button', { name: 'Remove from gallery' }).click();

    await expect(page.getByText('No orders yet')).toBeVisible();
    expect(removeRequests).toEqual(['DELETE']);
  });
});
